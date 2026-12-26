import { useState } from 'react'
import { useApi } from '../hooks/useApi'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { TimeSeriesChart } from '../components/TimeSeriesChart'

import type { SteoPageData, SteoIndex } from '../types/steo'
import { SteoMarket } from '../components/SteoMarket'
import { SteoBreakdown } from '../components/SteoBreakdown'
import { DataFreshness } from '../components/DataFreshness'
import { fetchJson } from '../lib/http.ts'
import { fixed, type Reading } from '../lib/numbers.ts'

async function request<T>(path: string, signal?: AbortSignal): Promise<T> {
  return fetchJson<T>(path, { signal, cache: 'no-store', failure: 'STEO data unavailable' })
}
const format = (value: Reading) => fixed(value, 3)
const panel = 'rounded-xl border border-edge bg-panel p-4 space-y-3'

export function SteoPage() {
  const index = useApi(signal => request<SteoIndex>('/api/steo', signal))
  const [vintage, setVintage] = useState('')
  const selected = vintage || index.data?.latest || ''
  const page = useApi(signal => selected ? request<SteoPageData>(`/api/steo?vintage=${encodeURIComponent(selected)}`, signal) : Promise.resolve(null), [selected])
  const [code, setCode] = useState('balance')
  if (index.loading) return <LoadingState label="Loading STEO releases…" />
  if (index.error || !index.data) return <ErrorState message={index.error || 'No STEO releases collected'} />
  const data = page.data?.vintage === selected ? page.data : null
  const header = <>
    <PageHeader
      sources={['steo']}
      eyebrow="EIA · Monthly STEO vintages"
      title="Global Oil Balance & Forecasts"
      subtitle="Petroleum and other liquids. Every release retains its original forecast curve and reported history."
    />
    <div className={`${panel} flex flex-wrap items-center gap-4`}>
      <label>Release <select
        aria-label="STEO release"
        className="ml-2 bg-hover p-2"
        value={selected}
        onChange={e => setVintage(e.target.value)}
      >
        {[...index.data.vintages].reverse().map(v => <option key={v.vintage}>
          {v.vintage}
        </option>)}
      </select></label>
      {data && <><span className="text-sm text-muted">{data.released ? `Published ${data.released}` : 'Publication date unverified'} · {index.data.vintages.length} stored vintages / {index.data.discovered_count} discovered archive workbooks · prepared {index.data.updated_at.slice(
        0,
        10
      )}{index.data.latest_source_checked_at ? ` · latest source checked ${index.data.latest_source_checked_at.slice(
        0,
        10
      )}` : ''}</span>
      {data.publication.archive_listed_date && data.publication.archive_listed_date !== data.released && <span className="text-sm text-muted">Archive lists {data.publication.archive_listed_date}</span>}
      {data.publication.workbook_correction_date && <span className="text-sm text-muted">Workbook corrected {data.publication.workbook_correction_date}</span>}
      {data.publication.publication_source && <a className="text-accent-text text-sm" href={data.publication.publication_source} target="_blank" rel="noreferrer">Publication evidence ↗</a>}
      <a className="text-accent-text text-sm" href={data.source} target="_blank" rel="noreferrer">Official workbook ↗</a></>}
    </div>
  </>
  if (page.loading) return <div className="space-y-5">{header}<LoadingState label="Loading STEO release…" /></div>
  if (!data || page.error) return <div className="space-y-5">{header}<ErrorState
    message={page.error || (page.data ? `The server returned a different STEO release. Expected ${selected}.` : 'STEO release unavailable')}
  /></div>
  const activeCode = data.series[code] ? code : data.series.balance ? 'balance' : 'wtipuus'
  const meta = data.series[activeCode]
  const points = data.curves[activeCode]
  const chart = points.map(p => ({
    date: `${p.period}-01`,
    historical: p.status === 'historical' ? p.value : null,
    forecast: p.status === 'estimate_forecast' ? p.value : null,
    previous: p.previous
  }))
  const latestPeriod = (data.curves.balance || []).find(p => p.period >= data.vintage)
  const overview = (data.curves.papr_world || []).map(p => {
    const demand = (data.curves.patc_world || []).find(q => q.period === p.period)
    return {
      date: `${p.period}-01`,
      supply: p.status === 'historical' ? p.value : null,
      supplyForecast: p.status === 'estimate_forecast' ? p.value : null,
      demand: demand?.status === 'historical' ? demand.value : null,
      demandForecast: demand?.status === 'estimate_forecast' ? demand.value : null
    }
  })
  return <div className="space-y-5">
    {header}
    {index.data.failures.length > 0 && <p className="text-amber-300">Collection incomplete: {index.data.failures.map(f => `${f.vintage}: ${f.error}`).join('; ')}. Showing committed releases.</p>}
    {(data.coverage_notes || []).map(note => <p className="text-amber-300 text-sm" key={note}>{note}</p>)}
    {(data.classification_warnings || []).length > 0 && <p className="text-amber-300 text-xs">Source formatting is inconsistent for {data.classification_warnings.length} cells. Values for months not complete at publication are classified as estimates / forecasts.</p>}
    {latestPeriod && <p className={panel}>{latestPeriod.period} implied balance: <b>{format(latestPeriod.value)} mb/d</b> · {format(latestPeriod.volume == null ? null : Math.abs(latestPeriod.volume))} million bbl {latestPeriod.value >= 0 ? 'build' : 'draw'} · {latestPeriod.status === 'historical' ? 'Reported history' : 'Estimate / forecast'}</p>}
    {overview.length > 0 && <section className={panel}>
      <h2 className="font-semibold">Global liquids supply and demand · mb/d</h2>
      <DataFreshness sources={['steo']} />
      <p className="text-xs text-muted">Solid: EIA historical values. Dashed: estimates / forecasts. Reported history can be revised.</p>
      <TimeSeriesChart
        data={overview}
        unit="mb/d"
        lineType="linear"
        showBrush
        series={[
          {
            key: 'supply',
            name: 'Supply · historical',
            color: '#4cc9f0'
          },
          {
            key: 'supplyForecast',
            name: 'Supply · estimate / forecast',
            color: '#4cc9f0',
            dashed: true
          },
          {
            key: 'demand',
            name: 'Demand · historical',
            color: '#f5b942'
          },
          {
            key: 'demandForecast',
            name: 'Demand · estimate / forecast',
            color: '#f5b942',
            dashed: true
          }
        ]}
      />
    </section>}
    <SteoBreakdown data={data} />
    <section className={panel}>
      <label className="font-semibold">Series / country / region <select
        aria-label="STEO series"
        className="ml-2 max-w-full bg-hover p-2 text-sm"
        value={activeCode}
        onChange={e => setCode(e.target.value)}
      >
        {Object.entries(data.series).map(([id, s]) => <option
          key={id}
          value={id}
        >{s.label} · {id} · {s.unit}</option>)}
      </select></label>
      <DataFreshness sources={['steo']} />
      <p className="text-xs text-muted">{meta.context} · {meta.table} · Previous month: {data.previous_vintage || 'not collected'} · Revisions appear only for matching definitions.</p>
      <TimeSeriesChart
        data={chart}
        unit={meta.unit}
        zeroLine={activeCode === 'balance'}
        lineType="linear"
        showBrush
        series={[
          {
            key: 'historical',
            name: 'Reported history',
            color: '#4cc9f0'
          },
          {
            key: 'forecast',
            name: 'Estimate / forecast',
            color: '#4cc9f0',
            dashed: true
          },
          {
            key: 'previous',
            name: 'Previous release',
            color: '#f5b942',
            dashed: true
          }
        ]}
      />
      <div className="max-h-80 overflow-auto">
        <table className="w-full text-left text-xs">
          <thead>
            <tr>
              {[
                'Month',
                'Status',
                `Value (${meta.unit})`,
                'Previous',
                'Previous status',
                'Revision',
                ...(activeCode === 'balance' ? [
                  'Implied volume (million bbl)',
                  'Volume revision (million bbl)'
                ] : [])
              ].map(h => <th
                className="p-2"
                key={h}
              >
                {h}
              </th>)}
            </tr>
          </thead>
          <tbody>
            {points.map(p => <tr
              className="border-t border-edge"
              key={p.period}
            >
              <td className="p-2">
                {p.period}
              </td>
              <td>
                {p.status === 'historical' ? 'Reported history' : 'Estimate / forecast'}
              </td>
              <td>
                {format(p.value)}
              </td>
              <td>
                {format(p.previous)}
              </td>
              <td>
                {p.previous_status === 'historical' ? 'Reported history' : p.previous_status === 'estimate_forecast' ? 'Estimate / forecast' : '—'}
              </td>
              <td>
                {format(p.revision)}
              </td>
              {activeCode === 'balance' && <>
                <td>
                  {format(p.volume)}
                </td>
                <td>
                  {format(p.volume_revision)}
                </td>
              </>}
            </tr>)}
          </tbody>
        </table>
      </div>
      <details className="text-xs text-muted">
        <summary>Source definitions and notes</summary>
        {(data.table_notes[meta.table] || []).map(n => <p
          className="mt-2"
          key={n}
        >
          {n}
        </p>)}
        <p className="mt-2">Workbook SHA-256: {data.sha256}</p>
      </details>
    </section>
    <section className={panel}>
      <h2 className="font-semibold">Historical forecasts versus later reported history</h2>
      <DataFreshness sources={['steo']} />
      <p className="text-xs text-muted">Forecast minus latest subsequently reported value in the stored archive; same series definition. Select an older
        release to see realized forecast errors.</p>
      <div className="max-h-64 overflow-auto">
        <table className="w-full text-xs text-left">
          <thead>
            <tr>
              <th>Series</th>
              <th>Month</th>
              <th>Forecast</th>
              <th>Reported</th>
              <th>Error</th>
              <th>Unit</th>
              <th>Reported release</th>
            </tr>
          </thead>
          <tbody>
            {data.errors.filter(e => e.series === activeCode).map(e => <tr key={e.period}>
              <td>
                {e.series}
              </td>
              <td>
                {e.period}
              </td>
              <td>
                {format(e.forecast)}
              </td>
              <td>
                {format(e.reported)}
              </td>
              <td>
                {format(e.error)}
              </td>
              <td>
                {meta.unit}
              </td>
              <td>
                {e.reported_vintage}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>
      {!data.errors.some(e => e.series === activeCode) && <p className="text-xs text-muted">No comparable later reported values for this selection.</p>}
    </section>
    <section className={panel}>
      <h2 className="font-semibold">Forecast revision spread across EIA vintages</h2>
      <DataFreshness sources={['steo']} />
      <p className="text-xs text-muted">Range of forecasts available by the selected release for each target month. Descriptive revision variability.
        Separately published options-implied uncertainty and futures comparisons appear below; independent forecaster
        consensus is unavailable from this single source.</p>
      <div className="max-h-64 overflow-auto">
        <table className="w-full text-xs text-left">
          <thead>
            <tr>
              <th>Series</th>
              <th>Target month</th>
              <th>Releases</th>
              <th>Minimum</th>
              <th>Maximum</th>
              <th>Range</th>
              <th>Unit</th>
            </tr>
          </thead>
          <tbody>
            {data.spreads.filter(s => s.series === activeCode).map(s => <tr key={s.period}>
              <td>
                {s.series}
              </td>
              <td>
                {s.period}
              </td>
              <td>
                {s.count}
              </td>
              <td>
                {format(s.min)}
              </td>
              <td>
                {format(s.max)}
              </td>
              <td>
                {format(s.range)}
              </td>
              <td>
                {meta.unit}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>
      {!data.spreads.some(s => s.series === activeCode) && <p className="text-xs text-muted">Spread is available for global supply, demand, balance, Brent and WTI with at least two comparable forecasts.</p>}
    </section>
    <SteoMarket data={data} />
    <details className={panel}>
      <summary>Coverage and methodology limits</summary>
      {data.limitations.map(l => <p
        key={l}
        className="text-xs text-muted"
      >
        {l}
      </p>)}
    </details>
  </div>
}
