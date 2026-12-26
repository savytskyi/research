import { fetchJson } from '../lib/http.ts'
import { useState } from 'react'
import { useApi } from '../hooks/useApi'
import type { MarketContextData } from '../../shared/types/marketContext'
import { TimeSeriesChart } from './TimeSeriesChart'
import { DataFreshness } from './DataFreshness'
import { localNumber } from '../lib/numbers.ts'

function revisionValue(value: unknown) {
  return typeof value === 'number' ? localNumber(value) : value == null ? '—' : JSON.stringify(value)
}

export function MarketContext({ view, country }: { view: string; country?: string }) {
  const { data, error, loading } = useApi(async signal => {
    return fetchJson<MarketContextData>(`/api/energy/market-context?view=${view}${country ? `&country=${encodeURIComponent(country)}` : ''}`, { signal, failure: 'Context data unavailable' })
  }, [view, country])
  const [selected, setSelected] = useState('')
  if (loading) return <p className="text-sm text-muted">Loading demand and market context…</p>
  if (error || !data) return <p className="text-sm text-amber-300">{error}</p>
  const active = data.series.find(s => s.id === selected) || data.series[0]
  return <section className="rounded-xl border border-edge bg-panel p-4 space-y-4">
    <h2 className="font-semibold">
      {view === 'weather' ? 'Probabilistic temperature outlooks' : 'Activity proxies and market context'}
    </h2>
    <DataFreshness sources={view === 'weather' ? [
      'noaa_weather',
      'market_context'
    ] : ['market_context']} />
    <p className="text-xs text-muted">Petroleum demand estimates remain in the existing demand views. TSA measures checkpoint travelers; operations count
      flights; vehicle miles measure road activity. None measures fuel volume. Observed cooling degree days describe
      weather exposure; CPC outlook probabilities describe forecast categories.</p>
    {!data.prepared_at ? <p className="text-sm text-amber-300">Context has not been synchronized.</p> : null}
    {active ? <>
      <select
        aria-label="Context indicator"
        className="bg-ink border border-edge rounded p-2 max-w-full"
        value={active.id}
        onChange={e => setSelected(e.target.value)}
      >
        {data.series.map(s => <option
          key={s.id}
          value={s.id}
        >
          {s.title}
        </option>)}
      </select>
      <p className="text-sm">{active.kind.replaceAll(
        '_',
        ' '
      )} · {active.frequency} · {active.unit} · latest {active.latest?.date || 'unavailable'}: {localNumber(active.latest?.value)}</p>
      {active.stale || active.check_stale || (active.status && active.status !== 'ok') ? <p className="text-sm text-amber-300">Source is stale, unavailable or its refresh failed. {active.detail}</p> : null}
      <div className="flex flex-wrap gap-4 text-sm">
        <span>{active.trading ? 'Previous quote' : 'Period change'} {active.unit === '%' ? `${localNumber(active.latest?.change_absolute == null ? null : active.latest.change_absolute * 100)} bps` : `${localNumber(active.latest?.change)}%`}</span>
        <span>YoY {localNumber(active.latest?.yoy)}%</span>
        {active.frequency === 'daily' && !active.trading ? <>
          <span>7D average {localNumber(active.latest?.average7)}</span>
          <span>7D vs prior 7D {localNumber(active.latest?.weekly_change)}%</span>
        </> : null}
        <span>Seasonal deviation {localNumber(active.latest?.seasonal_deviation)}%</span>
        <span>Prior 5Y percentile {localNumber(active.latest?.percentile5y)}</span>
      </div>
      <TimeSeriesChart
        data={active.points.map(p => ({
          date: p.date,
          value: p.value
        }))}
        series={[{
          key: 'value',
          name: active.title,
          color: '#4cc9f0'
        }]}
        unit={active.unit}
        height={260}
        numericTimeAxis
        lineType="linear"
      />
      <p className="text-xs text-muted"><a
        className="text-accent-text"
        href={active.source_url}
      >
        {active.source}
      </a> · checked {active.checked_at || 'unknown'} · last successful fetch {active.last_success_at || 'unknown'} · verified source publication {active.publication_date || 'unknown'} · provider series updated {active.provider_updated_at || 'unknown'} · new {active.new_observations ?? 'unknown'} / revised {active.revised_observations ?? 'unknown'} in latest source poll</p>
      {active.weekly_points?.length ? <div className="border-t border-edge pt-3">
        <h3 className="text-sm">Complete TSA weekly totals · Monday–Sunday</h3>
        <p className="text-sm">Latest complete week {active.latest_week?.date || 'unavailable'}: {localNumber(active.latest_week?.value)} travelers · WoW {localNumber(active.latest_week?.change)}% · 52-week YoY {localNumber(active.latest_week?.yoy)}%</p>
        <TimeSeriesChart
          data={active.weekly_points}
          series={[{
            key:'value',
            name:'Weekly travelers screened',
            color:'#a78bfa'
          }]}
          unit="travelers screened"
          height={200}
          numericTimeAxis
          lineType="linear"
        />
        <p className="text-xs text-muted">Partial weeks stay blank. Counts are not jet fuel consumption.</p>
      </div> : null}
    </> : null}
    {data.industrial_comparison?.length ? <div className="border-t border-edge pt-3">
      <h3 className="text-sm">Industrial production and road activity · first shared month = 100</h3>
      <TimeSeriesChart
        data={data.industrial_comparison}
        series={[
          {
            key: 'industrial',
            name: 'Industrial production (SA)',
            color: '#a78bfa'
          },
          {
            key: 'vehicle_miles',
            name: 'Vehicle miles (NSA)',
            color: '#4cc9f0'
          }
        ]}
        unit="index"
        height={240}
        numericTimeAxis
        lineType="linear"
      />
      <p className="text-xs text-muted">Latest 60 monthly periods, independently rebased at their first shared month. Industrial production is seasonally
        adjusted; vehicle miles are not. Seasonal swings and missing periods limit comparisons. Neither series measures petroleum demand.</p>
    </div> : null}
    {data.outlooks.map(o => <div className="border-t border-edge pt-3 space-y-2" key={o.horizon}>
      <h3>{o.horizon}-day NOAA CPC outlook</h3>
      <p className="text-xs text-muted">Issued {o.publication_date || 'unknown'} · valid {o.valid_start || 'unknown'}–{o.valid_end || 'unknown'} · checked {o.checked_at || 'unknown'}</p>
      {o.status !== 'ok' || o.stale ? <p className="text-amber-300 text-sm">Outlook unavailable, stale, expired or refresh failed. {o.detail}</p> : null}
      <p className="text-sm">
        {o.categories?.map(c => `${c.category} normal: ${localNumber(c.minimum_probability)}–${localNumber(c.maximum_probability)}%`).join(' · ') || 'No probabilities collected'}
      </p>
      <p className="text-xs text-muted">{o.interpretation} <a
        className="text-accent-text"
        href={o.source_url}
      >NOAA source</a></p>
    </div>)}
    <details className="text-xs">
      <summary className="cursor-pointer">Release and revision research · {data.revisions.length} recent captured changes</summary>
      <p className="my-2 text-muted">First-seen dates prove local capture. Unknown publication dates stay unknown. Source update timestamps are separate
        from original publication. This table is a bounded recent sample, not a complete historical availability record.</p>
      <div className="max-h-80 overflow-auto">
        <table className="w-full text-left">
          <thead>
            <tr>
              {[
                'Series / period',
                'Change',
                'Previous → current',
                'First seen',
                'Verified publication / provider update'
              ].map(t => <th
                className="p-2"
                key={t}
              >
                {t}
              </th>)}
            </tr>
          </thead>
          <tbody>
            {data.revisions.map((r,i) => <tr
              className="border-t border-edge"
              key={i}
            >
              <td className="p-2">{r.title} · {r.period} · {r.unit}</td>
              <td>
                {r.kind}
              </td>
              <td className="max-w-xs break-words">{revisionValue(r.previous)} → {revisionValue(r.current)}</td>
              <td>
                {r.first_seen_at}
              </td>
              <td>{r.publication_date || 'unknown'} / {r.source_updated_at || 'unknown'}</td>
            </tr>)}
          </tbody>
        </table>
      </div>
    </details>
    <p className="text-xs text-muted">{data.methodology}</p>
  </section>
}
