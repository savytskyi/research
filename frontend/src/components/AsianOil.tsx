import { fetchJson } from '../lib/http.ts'
import { useState } from 'react'
import { Methodology } from './EnergyExplorer'
import { useApi } from '../hooks/useApi'
import { TimeSeriesChart } from './TimeSeriesChart'
import type { AsianOilData } from '../../shared/types/asianOil'
import { asianChartPoints, asianMeasure } from '../lib/asianOil'
import { DataFreshness } from './DataFreshness'
import { localNumber, type Reading } from '../lib/numbers.ts'

const number = (value: Reading) => localNumber(value, 3)
const metrics: Record<string, string[]> = {
  consumption: ['consumption'],
  refining: [
    'throughput',
    'utilization'
  ],
  inventories: ['stocks'],
  production: ['production'],
  trade: [
    'imports',
    'exports'
  ]
}
export function AsianOil({ country, section }: { country?: string; section: string }) {
  const [selected, setSelected] = useState('')
  const [mode, setMode] = useState('value')
  const data = useApi(async signal => {
    return fetchJson<AsianOilData>(`/api/energy/asian-oil${country ? `?country=${country}` : ''}`, { signal, failure: 'Asian official oil data has not been prepared. Run python sync_all.py.' })
  }, [country])
  const choices = (data.data?.series || []).filter(s => !metrics[section] || metrics[section].includes(s.metric))
  const activeId = choices.find(s => s.id === selected)?.id || choices[0]?.id
  const history = useApi(async signal => {
    if (!activeId) return null
    return fetchJson<AsianOilData>(`/api/energy/asian-oil?id=${activeId}${country ? `&country=${country}` : ''}`, { signal, failure: 'Asian official history unavailable' })
  }, [country, activeId])
  if (data.loading) return <p className="text-xs text-muted">Loading Asian official oil data…</p>
  if (!data.data || data.error) return <p className="text-xs text-muted">{data.error}</p>
  const payload = data.data
  const active = history.data?.series.find(s => s.id === activeId) || choices.find(s => s.id === activeId) || choices[0]
  const chartMode = asianMeasure(mode, active?.metric)
  const latest = active?.points.at(-1)
  const periodWord = active?.frequency === 'weekly' ? 'week' : active?.frequency === 'annual' ? 'year' : 'month'
  const changeWord = active?.frequency === 'weekly' ? 'WoW' : active?.frequency === 'annual' ? 'YoY' : 'MoM'
  const combined = payload.combined_periods.filter(p => !metrics[section] || metrics[section].includes(String(p.metric)))
  return <section className="rounded-xl border border-edge bg-panel p-4 space-y-4" aria-label="Asian official petroleum statistics">
    <h2 className="font-semibold">Asian official petroleum statistics</h2>
    <DataFreshness sources={['asian_oil']} />
    <p className="text-[11px] text-muted">Prepared {payload.published_at}</p>
    <Methodology><p>{payload.regional_coverage.definition}</p></Methodology>
    {payload.publication?.status === 'partial' ? <p className="text-amber-300 text-xs">Some providers could not be prepared; verified histories are retained where available. {payload.publication.errors?.join('; ')}</p> : null}
    {payload.publication?.status === 'error' ? <p className="text-amber-300 text-xs">Last preparation failed; displaying the last published dataset. {payload.publication.errors?.join('; ')}</p> : null}
    {active ? <>
      <div className="flex flex-wrap gap-3 text-xs">
        <label>Country / product / flow<select
          aria-label="Asian oil series"
          className="block max-w-xl rounded border border-edge bg-ink p-2"
          value={activeId}
          onChange={e => {
            setSelected(e.target.value)
            setMode('value')
          }}
        >
          {choices.map(s => <option
            key={s.id}
            value={s.id}
          >{s.country} · {s.source} · {s.title} · {s.scope} · {s.frequency || 'monthly'} · {s.unit}</option>)}
        </select></label>
        <label>Measure<select
          className="block rounded border border-edge bg-ink p-2"
          value={chartMode}
          onChange={e => setMode(e.target.value)}
        >
          {[
            [
              'value',
              'Reported level'
            ],
            [
              'mom',
              `${changeWord} change${active.metric === 'utilization' ? ' (pp)' : ''}`
            ],
            [
              'yoy',
              `${active.frequency === 'weekly' ? '52-week' : 'YoY'} change${active.metric === 'utilization' ? ' (pp)' : ''}`
            ],
            ...(active.metric === 'utilization' ? [[
              'utilization_change_pp',
              `${changeWord} percentage points`
            ]] : [
              [
                'mom_pct',
                `${changeWord} %`
              ],
              [
                'yoy_pct',
                `${active.frequency === 'weekly' ? '52-week' : 'YoY'} %`
              ]
            ]),
            [
              'ma3',
              `3-${periodWord} average`
            ],
            [
              'ma12',
              `12-${periodWord} average`
            ],
            ...(active.metric === 'stocks' ? [[
              'seasonal_deviation',
              `Deviation from prior five matching ${periodWord}s`
            ]] : [])
          ].map(([key, label]) => <option
            key={key}
            value={key}
          >
            {label}
          </option>)}
        </select></label>
      </div>
      <p className="text-xs text-muted">
        {active.definition}
        {active.personal_use_only ? ' PAJ accumulated history is retained for personal use; third-party disclosure requires approval.' : ''}
      </p>
      <p className="text-sm">{latest?.period} · {number(latest?.value)} {active.unit} · Original: {number(latest?.original_value)} {latest?.original_unit} · {active.frequency === 'weekly' ? '52-week' : 'YoY'} {number(active.metric === 'utilization' ? latest?.yoy : latest?.yoy_pct)}{active.metric === 'utilization' ? ' pp' : '%'}</p>
      {history.error ? <p className="text-xs text-amber-300">
        {history.error}
      </p> : history.loading ? <p className="text-xs text-muted">Loading full history…</p> : <TimeSeriesChart
        data={asianChartPoints(
          active.points,
          active.frequency
        )}
        series={[{
          key: chartMode,
          name: chartMode === 'value' ? active.title : chartMode,
          color: '#4cc9f0'
        }]}
        unit={chartMode === 'utilization_change_pp' || (active.metric === 'utilization' && [
          'mom',
          'yoy'
        ].includes(chartMode)) ? 'pp' : chartMode.endsWith('_pct') ? '%' : active.unit}
        lineType="linear"
      />}
      <p className="text-xs text-muted"><a
        href={latest?.source_url || active.source_url}
        className="text-accent-text"
      >
        {active.source}
      </a> · {active.coverage.first}–{active.coverage.last} · {active.coverage.observations} observations · {active.coverage.missing_periods ?? active.coverage.missing_months} missing {active.coverage.period_unit || 'months'} · Poll {active.poll_status}{active.stale ? ' · stale' : ''}</p>
    </> : <p className="text-xs text-muted">No verified {section} series for this selection.{section === 'refining' ? ' Refinery utilization is unavailable without a verified capacity denominator.' : ''}</p>}
    {!country && choices.length ? <details className="text-xs">
      <summary>Country observations and inventory trends · separate scopes and units</summary>
      <p className="text-muted my-2">Latest snapshots can have different dates. Common-period comparisons are shown separately below; no regional sum is calculated.</p>
      <table className="w-full text-left">
        <thead>
          <tr>
            <th>Country / source / flow</th>
            <th>Period / frequency</th>
            <th>Value / unit</th>
            <th>YoY %</th>
            <th>3-period average</th>
          </tr>
        </thead>
        <tbody>
          {choices.map(s => <tr key={s.id}>
            <td>{s.country} · {s.source} · {s.title}</td>
            <td>{s.points.at(-1)?.period} · {s.frequency || 'monthly'}</td>
            <td>{number(s.points.at(-1)?.value)} {s.unit}</td>
            <td>
              {number(s.points.at(-1)?.yoy_pct)}
            </td>
            <td>
              {number(s.points.at(-1)?.ma3)}
            </td>
          </tr>)}
        </tbody>
      </table>
    </details> : null}
    {combined.length ? <details className="text-xs text-muted">
      <summary>NBS combined January–February observations</summary>
      {combined.map((p, i) => <p key={i}>{String(p.title)} · {p.period_start}–{p.period_end} · {number(p.value)} {String(p.unit)} · <a
        className="text-accent-text"
        href={p.source_url}
      >Release</a></p>)}
    </details> : null}
    {!country && payload.comparisons?.length ? <details className="text-xs text-muted">
      <summary>Country comparisons at a common reporting period</summary>
      <p className="my-2">Partial regional coverage. Values use their source units and survey definitions; growth rates describe each country independently.</p>
      {payload.comparisons.filter(g => !metrics[section] || metrics[section].includes(g.metric)).map(g => <div
        key={`${g.product}-${g.metric}`}
        className="my-3"
      >
        <p>{g.product.replaceAll(
          '_',
          ' '
        )} · {g.metric} · {g.period}</p>
        <table className="w-full text-left">
          <thead>
            <tr>
              <th>Country / source</th>
              <th>Value / unit</th>
              <th>YoY %</th>
              <th>Survey scope</th>
            </tr>
          </thead>
          <tbody>
            {g.rows.map(r => <tr key={r.id}>
              <td>{r.country} · {r.source}</td>
              <td>{number(r.value)} {r.unit}</td>
              <td>
                {number(r.yoy_pct)}
              </td>
              <td title={r.definition}>
                {r.scope}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>)}
    </details> : null}
    <details className="text-xs text-muted">
      <summary>Source access, restrictions and coverage</summary>
      {Object.entries(payload.sources).map(([key, s]) => <div
        className="mt-2"
        key={key}
      >
        <p><a
          className="text-accent-text"
          href={s.terms}
        >
          {s.source}
        </a>: {s.enabled ? s.status || 'awaiting collection' : 'disabled'} · {s.access} {s.permission} {s.history} {s.detail}</p>
        {s.enabled && s.backfill ? <p className="mt-1">Downloaded {s.backfill.downloaded_documents ?? s.backfill.collected_documents} reports · Validated reports: {s.backfill.collected_documents}/{s.backfill.discovered_documents} ({number(s.backfill.known_documents_pct)}%) · {s.backfill.remaining_documents} remaining · {s.backfill.failed_documents.length} failed · Observations {s.backfill.earliest_observation || '—'}–{s.backfill.latest_observation || '—'} · {s.backfill.historical_complete ? 'Published archive validated' : 'Historical coverage incomplete'} · {s.backfill.completion_scope}. Discovery {s.backfill.discovery_complete ? 'finished for this index' : 'continues automatically'}.{s.backfill.unresolved_quality_issues.length ? ` ${s.backfill.unresolved_quality_issues.length} unresolved quality issues.` : ''}</p> : null}
        {s.rejections?.map(r => <p
          key={r.url}
          className="text-amber-300"
        ><a href={r.url}>Rejected report: {r.title}</a> · {r.error}</p>)}
      </div>)}
      {payload.limitations.map(s => <p
        className="mt-2"
        key={s}
      >
        {s}
      </p>)}
    </details>
  </section>
}
